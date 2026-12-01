# SPCOM source-bound RMB mailbox

Historical runtime results below belong to the pinned full06/full18/full19 candidates.
The targeted mainline integration and its separate validation are described in
[spss-mainline-integration.md](spss-mainline-integration.md).

The optional `-M tb371fc,spcom-reference=on` profile provides the nine-word
RMB control group consumed by the fixed Lenovo SPCOM and PIL drivers. It
reuses `/machine/spss-irq-mask`, so `0x01881028` has one owner. The
default remains off. The separate `spss-emulation-reference=absent`
profile and its four read-only input words are unchanged.

This is a digital mailbox and interrupt-latch reference. It creates no
Secure Processor, firmware execution/authentication, PAS service or remote
RPMSG endpoint. No timer generates PBL_DONE or SW_INIT_DONE.

## Fixed sources

All three files are from [Lenovo commit
9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1).

| File | Git blob | Contract |
| --- | --- | --- |
| [drivers/soc/qcom/spcom.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/spcom.c) | `c15239bb9ac08edf02dabd5c78500f7cff180cde` | Local powerup, restart with preloaded argument, SSR SET, DT addresses/bits |
| [drivers/soc/qcom/subsys-pil-tz.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/subsys-pil-tz.c) | `68ea839c635556f75665f9613c63a498d824bf22` | IRQ status/mask/clear, error/spare reads and initialization acknowledgement |
| [arch/arm64/boot/dts/vendor/qcom/kona.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona.dtsi) | `938d949ede903fc0bed8e1560d0c5c46c9145f97` | SPCOM lines 3378–3392 and PIL resources/IRQ lines 3893–3925 |

The production Image's `spcom_local_powerup+0x34` is a 32-bit error-word
load. The preserved full17 original-input run recorded an unmapped read at
physical `0x0188103c` by `spdaemon`, followed by an external abort.
Disassembly and this fixed source agree that any nonzero value logs an
error; zero leads to a guest store of the two initialization bits. Neither
branch polls the error word. This local correspondence does not establish
identity between the entire public source tree and production Image.

## Exact words

Nine separate four-byte regions cover 36 bytes; no adjacent word or page
is zero-filled. Region 0 retains the old mask contract. Regions 1–8 and
the IRQ output are created only when the option is on.

| Region | Physical word | Access | Behavior |
| --- | --- | --- | --- |
| 0 | `0x01881028` SP2SOC MASK | W32 | All 32 programmed bits retained; 1 masks a bit |
| 1 | `0x0188101c` SP2SOC STATUS | R32 | Actual latched bits 24/25, independent of mask |
| 2 | `0x01881020` SP2SOC SET | W32 | Write-one-set of bits 24/25 only |
| 3 | `0x01881024` SP2SOC CLEAR | W32 | Write-one-clear of bits 24/25 only |
| 4 | `0x01881030` SOC2SP SET | W32 | Latches SSR bit 0; no remote acknowledgement |
| 5 | `0x0188103c` RMB ERROR | R32 | Zero: no external producer has reported an error |
| 6 | `0x0188200c` ERROR SPARE0 | R32 | Same zero reference input |
| 7 | `0x01882010` ERROR SPARE1 | R32 | Same zero reference input |
| 8 | `0x01882014` ERROR SPARE2 | R32 | Same zero reference input |

SPARE0/1 come from fixed PIL reads at SPARE2 minus eight/four bytes. See
[the exact register manifest](spcom-mailbox-registers.json).

The error inputs have no producer. Their zero values are explicit digital
reference inputs, not measured silicon reset values or evidence of a
successful PBL/preloaded firmware. No invented error code substitutes for
an absent Secure Processor.

The fixed driver accepts a userspace request saying firmware is preloaded.
It temporarily replaces PIL's power-up callback and writes INIT_DONE on
the SP's behalf to avoid another load. The model reflects that actual
guest store. The unchanged driver may consequently complete its local
initialization wait and log success after acknowledging this
software-generated interrupt. Such logs do not demonstrate functional
SP firmware, authentication or a working remote channel.

## Latch and interrupt behavior

Only a valid guest SET adds SP2SOC bits. CLEAR removes exactly the written
bits; both operations are idempotent. STATUS exposes pending state before
masking. The output is high exactly when the mask has been programmed and
`(pending & ~mask_value) != 0`.

The original mask model has no known silicon reset mask. It retains
`mask_value=0, written=0` as an internal unknown placeholder; the new
output remains low until software supplies a mask. A guest write of zero
is a known all-unmasked value and is distinct from that placeholder.

The board connects to GIC SPI 352, guest INTID 384. The fixed DT specifies
rising-edge detection. The model supplies the latch-derived line, and the
GIC applies its guest-programmed policy. Clearing one of two unmasked bits
leaves the line high; it does not invent another rising edge.

SOC2SP bit 0 records an outbound request until reset. It neither drives the
SP2SOC IRQ nor changes error inputs, returns RPMSG data or causes a remote
reboot. There is no claimed remote delivery.

Callbacks require aligned 32-bit accesses in the stated direction.
Unsupported SET/CLEAR bits are rejected before modifying any latch. MASK
keeps its existing full-u32 write-only contract. Error/status writes,
SET/CLEAR/MASK reads, unsupported words and invalid callbacks are rejected.
A crossing access may be split by QEMU into constituent accesses; this
model does not claim atomic rejection of an original eight-byte access
that has already been split into valid word operations.

## Configuration, reset and migration

The machine option is immutable after creation. It sets both
`enabled-reference` and `mailbox-reference` on the existing device.
Selecting the device mailbox without its mask reference is rejected at
realize. With the option off, the original one-word behavior and 25-byte
main VMState layout are unchanged.

Reset clears both latches and returns the mask to its unknown state, then
drives the IRQ low. It generates no initialization event. Loading saved
state uses the saved mask/latches; it does not replay SET or reset them.

Enabled streams append `qcom-sm8250-spss-irq-mask/mailbox`, with 12 payload
bytes: immutable uint32 identity `0x524d4231` (RMB1), uint32 SP2SOC pending,
then uint32 SOC2SP pending. Post-load validates identity, permissible bits
and subsection presence against the selected option before driving the
IRQ. Both enabled-to-off and off-to-enabled configuration mismatches are
rejected. Off streams add no subsection. No independent IRQ-level value
is serialized.

## Runtime evidence

The full18 candidate, SHA256
`54d3e97ed010f942ff0deb9e751e6f1f036a46b847148c5309130e01b320044c`,
passed the independent normal guest fixture `test_spcom_mailbox.py`: **8/8
checks** across four normally reaped QEMU processes. Executed AArch64 code
verified software SET/MASK/CLEAR, rising-edge GIC INTID 384 delivery, reset,
and default/legacy controls. One QEMU-produced checkpoint was restored
without modifying its bytes. It saved a masked pending PBL notification
and an unmasked but clear INIT bit; after restore, a guest SET of INIT
produced the expected IRQ without reprogramming MASK. This tests the saved
mask, programmed flag and pending latch together. It does not establish a
live-high IRQ round trip or guest-observable restoration of the write-only
SOC2SP latch. See [the independent guest receipt](https://github.com/cyjin-yl/qemu-tb371fc/blob/b2705408fdd5c67753b098fcbb1201a681d504b8/tb371fc/evidence/spcom-mailbox-runtime.json).

The existing mask/default contract also passed **13/13 selected normal
QTest checks**: eight ordinary cases, default-off, paused TCG, and three
unmodified 25-byte checkpoint round trips covering unknown,
driver-programmed and known-zero mask states. Those checks did not execute
guest CPU code. All 16 processes acknowledged QMP quit and exited with
status 0; terminal socket observations were recorded separately as 15 peer
resets and one EOF. Binary and loaded test/helper hashes were unchanged.

The first legacy-wrapper attempt is retained as a failure: its first
check passed, but its post-quit cleanup expected EOF and received
ECONNRESET after the process exited with status 0. The corrected wrapper
accepts those two terminal closure forms only after successful quit/reap
checks. It changes neither the model nor the existing test assertions.
See [the full18 build and runtime record](https://github.com/cyjin-yl/qemu-tb371fc/blob/b2705408fdd5c67753b098fcbb1201a681d504b8/tb371fc/evidence/docbulk-full18-runtime.json).
These executions establish the guest-driven mailbox contract; remote SP
firmware execution and availability remain outside the implemented profile.
