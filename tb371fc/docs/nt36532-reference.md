# NT36532 host touch report reference

Enable with `-M tb371fc,geni-spi-reference=on,nt36532-reference=on`.
Both profiles default off. Enabling the touchscreen without the SPI controller
fails machine creation. The profile is immutable and migration checks it.

This endpoint adds an actual data path: a QEMU absolute pointer event changes
an NT36532 report, raises TLMM GPIO68, and can be fetched over wrapper 2 SE0 SPI
CS0 through the existing clocked GENI FIFO or SMMU-translated DMA engine.
The ordinary QMP `input-send-event` command and QEMU display pointer backend
use the same handler. The board wires active-low reset to TLMM GPIO56 data/OE,
so a floating GPIO does not accidentally hold the controller in reset.

## Source and wire contract

The protocol follows Lenovo's published driver, pinned to
[`tem423/android_kernel_lenovo_tb371fc` at `9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/input/touchscreen/nt36532):

* `nt36xxx.c`: `CTP_SPI_READ`, `CTP_SPI_WRITE`, page selection, trim probe,
  `nvt_ts_work_func` and the 108-byte point report parser.
* `nt36xxx.h`: rising-edge `INT_TRIGGER_TYPE`, 1840 by 2944 dimensions,
  tenfold coordinate resolution, and point packet size.
* `nt36xxx_mem_map.h`: NT36532 trim, event, reset, boot-ready and CRC addresses.
* `nt36xxx_fw_update.c`: actual firmware reset/CRC requirements, which this
  reference does not claim to satisfy.

The board's delivered device tree places the peer at SPI CS0, reset GPIO56 and
IRQ GPIO68. Its GPIO IRQ flags do not override the driver's hardcoded rising
edge request. The TLMM offsets come from the existing SM8250 pin map:
GPIO56 at `0x538000`, GPIO68 at `0x944000`, relative to `0x0f000000`.

The implementation accepts page commands `ff, address>>15, address>>7` only
after all three bytes and CS release. Read commands discard exactly one dummy
byte after the command. Sequential transfers do not wrap across the 8 MiB
address boundary. The fixed ROM trim `20 00 00 32 65 03` survives the driver's
pre-probe zero write. The single-chip selection bit is zero:
the tablet has two chips in cascade. Both values were read on a tablet on 2026-12-31.

A full report has a coherent snapshot at read start, a contact record and
pressure in the vendor layout, and the vendor checksum. A short read leaves
the report pending. Completing all 108 bytes and releasing CS acknowledges it.
If a new input frame arrives during the read, it remains pending and IRQ is
lowered and raised at completion to deliver a new edge. Pending state, partial
transactions, reset/sleep state and the bounded SRAM window migrate.

For every published finger packet, including release, byte 65 of the
108-byte payload is 0xff. The [Lenovo parser](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/input/touchscreen/nt36532/nt36xxx.c#L1834-L1883)
stores the payload at offset one and interprets this field as
`point_data[66]`. A pen-enabled driver releases any previous pen state
on 0xff and rejects 0x00 as an unknown format. This field is outside
the first 65 bytes covered by the point checksum. The 14-byte pen
field ends in 0x01 to satisfy the [optional pen checksum](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/input/touchscreen/nt36532/nt36xxx.c#L1419-L1447),
which the pinned build disables. Reset and sleep still
clear the entire buffer without publishing an event. Migration retains
already queued bytes, including those from older senders.

For this single-contact reference, a press followed by release before the
first SPI read produces two reports. A complete read retires the press and
raises a fresh edge for the release. The same rule protects an unread release
when a new press arrives. The pending packet and latest host state migrate
using the existing fields. Hover does not queue empty reports. Motion within
a contact and additional transitions before the pending packet is consumed
can coalesce. This policy does not specify a hardware FIFO depth.

## Deliberate reference limits

This is one host-pointer contact, not a model of the touchscreen's processor
or capacitive sensor. Firmware is not executed, and neither a boot-ready write
nor a reset command fabricates firmware-ready or CRC-success status.
`/machine/nt36532` exposes read-only `firmware-executed=false` along with
`report-pending` and `reset-held` for diagnosis. Standalone firmware-status
register reads return zero; full touch packet reads use the report stream even
where its tail overlaps those register offsets.

The explicitly bounded `[0, 0x120000)` reference SRAM stores and returns actual
SPI-written bytes; this capacity is a reference choice, not a claim of the
chip's complete physical memory map. Unsupported XDATA reads return `0xff`
with an unimplemented-access log. Unsupported commands do not acknowledge
success. Hardware reset clears SRAM. Software/bootloader resets clear pending
input but preserve reference SRAM. Sleep and gesture-mode commands suppress
input and clear pending and deferred contact data. Gesture decoding, stylus,
multiple contacts, firmware execution and hardware CRC are outside this
profile.

The host reference input remains usable after reset without claiming that the
vendor firmware ran. Therefore passing this test proves the QEMU input and
transport path; it does not prove that the complete stock Android touchscreen
firmware-update path or Android input service accepted the device.

## Validation

Run after the normal QEMU build:

```sh
python3 tb371fc/tests/test_nt36532_reference.py \
    --qemu /absolute/path/to/qemu-system-aarch64 \
    --out /new/path/to/nt36532-acceptance
```

The test drives real QEMU QMP input and qtest MMIO, the source-derived TLMM
registers, clocked GENI SPI, nonidentity SMMU DMA, and file migration. It checks
identity, SRAM, honest unavailable firmware status, report parsing/checksum,
short-read behavior, complete-read acknowledgement, release events,
mid-transfer report coherence and reassertion, migration, GPIO reset and sleep.
Its `result.json` records the exact QEMU and test hashes and each assertion.
