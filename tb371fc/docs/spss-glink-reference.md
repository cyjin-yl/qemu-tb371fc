# SPSS GLINK registration reference

Historical runtime results below belong to the pinned full06/full18/full19 candidates.
The targeted mainline integration and its separate validation are described in
[spss-mainline-integration.md](spss-mainline-integration.md).

`-machine tb371fc,spss-glink-reference=on` adds the three exact write-only resources consumed by the fixed Lenovo SPSS GLINK registration path. The option defaults to off and is independent of `spcom-reference`.

The device records a guest-owned shared-memory descriptor and an outbound notification word. It does not create an SPU peer, consume a transmit FIFO, produce receive data, acknowledge VERSION or channel-open commands, or signal an incoming QSEE interrupt. A successful register store establishes only that the local write was accepted.

## Fixed sources and observed need

The source manifest is [spss-glink-registers.json](spss-glink-registers.json). All vendor paths are pinned to commit `9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`.

The fixed [qcom_glink_spss.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/rpmsg/qcom_glink_spss.c) allocates SMEM item 478 for remote processor 8. Its layout is six little-endian 32-bit configuration fields (24 bytes), a 2048-byte transmit FIFO and a 2048-byte receive FIFO: `0x1018` bytes in total. The Linux driver allocates and updates this memory through qcom_smem. It then advertises the physical address with a little-endian 64-bit store and the size with a little-endian 32-bit store.

The fixed [kona.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona.dtsi) supplies the exact two advertisement resources and the outbound mailbox resource. The fixed [qcom-apcs-ipc-mailbox.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/mailbox/qcom-apcs-ipc-mailbox.c) posts `BIT(channel)` as a 32-bit word; `qcom,kona-spcs-global` selects offset zero. There are 32 possible channel bits, while this GLINK consumer uses channel zero.

After installing its receive handler, [qcom_glink_native.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/rpmsg/qcom_glink_native.c) writes a VERSION message to the guest FIFO and posts the mailbox. Its local `mbox_client_txdone()` call is a software transmission-completion notification. It does not prove that a remote processor consumed the FIFO or sent a response.

In the preserved full18 native030 observation, the production kernel executed `STR X22,[X24]` in `qcom_glink_spss_register+0x308`. QEMU reported an unmapped 8-byte write at physical address `0x01885008`; the observed address value was `0x80903468`. The next instruction in the production sequence would store the size `0x1018`; that size write did not complete in the failing observation. This identifies the missing advertisement interface. It supplies no evidence of SPU firmware execution.

## Register contract

| Physical address | Bytes | Accepted access | Stored observation |
| --- | ---: | --- | --- |
| `0x01885008` | 8 | Aligned 64-bit write | Last guest descriptor address |
| `0x01885010` | 4 | Aligned 32-bit write | Last guest descriptor size |
| `0x0188501c` | 4 | Aligned 32-bit write | Last outbound channel-mask word |

All three leaves reject reads: the fixed consumers supply no readback contract. Contained unaligned or wrong-width accesses fail before modifying state. The QEMU bus may split accesses that cross MemoryRegion boundaries; this model does not claim transaction atomicity beyond the callback it receives.

Each accepted write sets a separate provenance bit. Reset clears the stored values and their known flags; those zero values are internal placeholders rather than claimed hardware reset values. An explicit guest write of zero is a known write and remains distinguishable from reset.

The advertised address and size are passive register contents. The model does not dereference the address or validate a descriptor by reading guest RAM. Outbound writes retain all 32 bits because the pinned mailbox controller exposes 32 channels. No write changes the guest FIFO, advances its tail, changes its receive head, or invokes an incoming interrupt. The name `last-send` denotes the last posted guest control word, not hardware pending or remote acknowledgement.

## Ownership and mapping

The registers belong to the existing `/machine/spss-irq-mask` device. With GLINK alone, the three SysBus regions are indices 1–3 after the legacy mask region. With SPCOM and GLINK together, they are indices 9–11 after the existing nine RMB leaves. The board asks the device for the actual index, so it does not assume that SPCOM is enabled.

The existing QSEE interrupt controller continues to own its two banks at `0x01886000` and `0x01888000`, connected to SPIs 348 and 349. GLINK's incoming interrupt is bank 0/channel 0 in the fixed DT. This reference does not connect its outbound notification to that input. Any future remote producer must implement the receive protocol explicitly.

SPCOM's guest-written INIT/PBL latches, its SPI 352 output and its existing reset/migration semantics remain separate. Their software-generated completion still does not prove that firmware is preloaded or running.

## Reset and migration

The legacy main payload remains version 1 with 25 bytes, and the SPCOM subsection remains 12 bytes with its original field order. GLINK off emits no new subsection.

GLINK on adds `qcom-sm8250-spss-irq-mask/glink`, version 1, with a 21-byte payload in this order: immutable `GLK1` profile (4 bytes), descriptor address (8), size (4), last posted word (4), and written mask (1). The profile and subsection presence must agree with the receiving configuration. Pre-load clears only the incoming presence marker and observed values; it does not change the configured profile. The parent validates presence in both directions, the three-bit written mask, and zero placeholders for unwritten fields before completing restore.

Reset clears all three observed values and known flags. Normal restore preserves accepted guest writes, including known zero. Neither reset nor restore accesses the advertised RAM, reposts the mailbox, or synthesizes an IRQ.

Read-only QOM properties expose profile, written flags and stored values for host diagnostics and structural checkpoint inspection. They are not guest MMIO readback and must not be described as remote acceptance.

## Validation status

The frozen full19 source tree `adbedc63701c77ec40b3493f586290efbd800d6a` completed a normal dependency build in 257.744 seconds. Its binary SHA256 is `a8122d00b3148e967674a816f71ea55faf1c7fd024f3f327f45af35b7b10b3eb`. The integrated paused-machine initialization check passed; that check is not guest runtime evidence.

| Executed suite on that binary | Result | Scope |
| --- | ---: | --- |
| Independent AArch64 GLINK consumer | 8/8 | Default-off, GLINK alone, SPCOM plus GLINK, exact CPU access directions and widths, unchanged descriptor/FIFOs and incoming IRQ state, reset and normal restore |
| Unchanged SPCOM guest fixture | 8/8 | Existing mailbox access, software notifications, real guest IRQ delivery, reset and one unmodified checkpoint restore |
| Existing normal mask regression | 13/13 | Ordinary/default-off/paused cases and three unmodified legacy 25-byte checkpoint round trips |

The GLINK guest writes the real shared-memory descriptor and VERSION header, then posts the three write-only controls. Its host transport uses only the fixture RAM mailbox: no QOM model-state oracle, host peripheral write or host IRQ injection is used. Three untouched QEMU-produced streams are inspected read-only: the source save, a save after one actual restore without rewriting the controls, and a save after reset. Their 21-byte GLINK payloads preserve the submitted address, size, last-send and written flags across restore and clear the reference placeholders on reset. This is serialization evidence for write-only state, not guest MMIO readback or peer acceptance. An explicit known-zero submission was not tested.

All 24 processes across the three passing suites acknowledge QMP quit, are waited for and reaped, and return zero without forced termination. The eight new GLINK/SPCOM processes finish with socket EOF; the 16 legacy-mask processes record peer reset after successful quit/reap. These terminals are recorded separately.

The first GLINK attempt is preserved as a fixture failure before GLINK-on was reached: the test wrote PMR `0xff` and incorrectly expected that exact readback, while the existing five-priority-bit GIC returned `0xf8`. The corrected fixture writes and strictly expects representable `0xf0`, which still admits the programmed `0x80` interrupt priority. The [fixed contract](../tests/spss-glink/contract.json) cites Arm IHI0069H's RAZ/WI rule. The model and QEMU binary did not change for this correction; all IRQ, pending/active, RAM and protocol assertions remain in place.

The actual component receipts are in [spss-glink-runtime.json](https://github.com/cyjin-yl/qemu-tb371fc/blob/b2705408fdd5c67753b098fcbb1201a681d504b8/tb371fc/evidence/spss-glink-runtime.json). The unchanged-input Android observation and its first failure belong in the separate full19 runtime/history records; the local guest suite alone does not establish Android boot completion, a GLINK peer or SPU firmware execution.
