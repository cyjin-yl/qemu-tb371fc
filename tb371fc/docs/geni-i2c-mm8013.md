# GENI SE3 and MM8013 reference endpoint

This default-off profile adds actual I2C byte transport to the existing SE3
controller at `0x98c000`, with a single MM8013 word endpoint at address `0x55`.
It does not simulate battery electrochemistry, invent measured state of charge,
run GENI firmware, implement the GPI/GSI engine, or modify the delivered DT.

## Source and reference policy

The pinned Lenovo 4.19 consumer is
[`i2c-qcom-geni.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/i2c/busses/i2c-qcom-geni.c)
(blob `c2fa581b8d1a450b32dfc956b0bf3e5d7bd213f3`), its compiled helper is
[`drivers/platform/msm/qcom-geni-se.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/platform/msm/qcom-geni-se.c)
(blob `032143296522fdc9696d173e7840b8484922caa3`), and its
[header](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/include/linux/qcom-geni-se.h)
has blob `3e2888af87c3c64ee0cafe082df9980aea53956d`.

SMBus word operations are one 3-byte write, or a 1-byte register-pointer write
followed by a 2-byte repeated-START read. Words are little endian. The driver
selects FIFO for messages up to 32 bytes and SE-DMA above that threshold; this
software choice does not prohibit shorter explicit DMA commands. STOP_STRETCH
is bit 2, the 7-bit address is bits 15:9, and each message gets a separate GENI
command. Address/data NACK produces CMD_FAILURE plus GP_IRQ1, which the driver
maps to -ENOTCONN (-107). DMA DONE is distinct from DMA RESET_DONE.

The fixed Lenovo tree lacks this tablet's MM8013 driver. Register contracts
are cross-checked against the later public
[smith-dog driver](https://github.com/smith-dog/kernel-tb371fc/blob/c3df39c507c11eebb124224bd34e3ab701b6d1f3/drivers/power/supply/qcom/mm8013c06_battery.c)
(blob `17589e09b002dbe25f14a9245e116ab3e1716d9d`), the
[bampudding revision](https://github.com/bampudding/linux_kernel_lenovo_tb371fc/blob/b1d4656796d72d75b0daf716d15e8ecfd671c3e0/drivers/power/supply/qcom/mm8013c06_battery.c)
(blob `811628ac0132e2ebd5de6b16b2842fafede25b57`), and
[upstream v6.12.114](https://github.com/gregkh/linux/blob/v6.12.114/drivers/power/supply/mm8013.c)
(blob `5bcfaeeda3db755e05a449cbfd6f0c72162b6890`). These later sources contain
software changes and are not claimed to equal the captured production Image.
The captured binary's probe was separately disassembled; its public
[probe analysis](../evidence/mm8013-original-probe-analysis.json) records that
a nonnegative final BATID read of zero is accepted, while a negative bus result
follows its failing cleanup path. Software cache/fallback values in later
drivers are not hardware measurement inputs.

## Enabling the profile

Use `-machine tb371fc,mm8013-reference=on`. This independently enables SE3;
`geni-i2c-enabled=on` may additionally enable the other eight original empty-bus
controllers. `/machine/geni-i2c-se3` owns the actual `i2c` bus and
`/machine/mm8013` is the endpoint. The GI22 identity replaces GI21 only for this
controller. Default-off does not create an I2CBus or add its migration section.

On SE3 only, the model returns zero for an aligned 32-bit read of
`SE_GENI_M_IRQ_CLEAR` (`0x618`) or `SE_GENI_TX_FIFOn` at `0x700` when the
bus is available. Firmware can read either field before writing it without
copying pending bits into a W1C acknowledgement or changing the FIFO, byte
progress or interrupt state. Writes to a full TX FIFO still fail.

Control register 0 accepts only a complete write-word value `0x0008`, after
which its read returns `0x0000` (UNKNOWN). It does not pretend to identify a
SWD/FMT/LINDE battery. Other control subcommands and the disabled vendor block
flash code are not modeled.

A raw sample `00=0101` (see below) replaces that `0x0000` with an ID you choose
(`0101` to `0103`). Upstream Linux only accepts `0x101` and `0x102`.
Which ID the tablet's battery has is not verified.

Linux 7.3 reads `SE_GENI_M_GP_LENGTH` (`0x910`) after every NACK to tell a
refused address (0) from a refused data byte. The read is rejected unless
`-global qcom-sm8250-geni-i2c.nack-length-reference=on` is given. The value is
inferred from the driver, not measured.

Optional frozen raw words are supplied with the device property, for example:

```text
-global mm8013-reference.raw-samples=06=0bb8;08=0fa0;14=fff6;30=114e
```

Pass the complete argument as one argv entry (quote it when using a shell).
These example numbers are synthetic test inputs, not tablet measurements.
Each hex `register=word` pair is unique and semicolon-separated. Allowed words
are `06 08 0a 0c 0e 12 14 16 18 1e 2a 2c 30 3c 72 74 76 78`.
The default is empty. Missing words NACK at START_RECV; they never silently
return normal battery readings. Only `0x30` is writable (charge-voltage control,
raw millivolts); a successful write makes that word readable without a sample.

Three-byte writes are staged until STOP or a valid repeated START. Truncated,
overlong, readonly, unsupported-control, cancelled and aborted writes do not
commit the staged word. A pointer-only write is legal and survives STOP. This
GI22/MM8013 reference profile accepts 1- or 2-byte reads only. Longer or zero
length READ/WRITE_READ commands fail before starting that command's address or
data phase or writing its DMA payload. If an earlier transaction still holds
the bus, the failure path releases it with NACK followed by FINISH and discards
its staged write. This is the current word endpoint's implementation boundary,
not a claim that the GENI hardware itself is limited to two bytes. No
block/autoincrement payload is synthesized.
Controller reset does not reset the independently powered endpoint. Machine
reset restores the configured samples and clears its pointer/control state.

## Transport, clocks and DMA

The 16-word TX/RX FIFOs carry real bytes. TX watermark requests payload; RX
watermark presents complete words and RX_LAST presents the final partial word.
CMD_DONE follows actual FIFO byte completion. DMA commands await the matching
PTR/ATTR/LEN descriptor written after M_CMD; only actual memory transfer can
produce DMA_DONE. Errors retain NACK or system-bus-error status and never set a
success bit. Cancel/abort/reset release the I2C bus and discard unfinished words.
A held transaction changing address is rescanned rather than accidentally
reusing QEMU I2C core's previous selected slave.

Virtual byte timing is a declared digital policy: nine serial bits per byte,
using the programmed SCL cycle and M_CLK divider with the real SE clock. It is
not measured silicon latency. No work completes before its virtual deadline;
status observation may settle an already elapsed deadline. Overflow cannot
create immediate or wrapped timers. Clock loss/change cancels active transport;
restoring a gate does not autonomously retry a command.

The captured wrapper0 has no context-bank child override. The compiled helper
maps SE-DMA through the wrapper itself, SID `0x5a3`; the separate GPI engine's
`0x5b6` is not substituted. The board uses the existing APPS SMMU address space,
with RAM-only DMA attributes and checked address arithmetic. Unknown or
unmapped translations fail; no direct system-RAM bypass is installed.

## Reset and migration

GI21 keeps its original 305-byte main v1 wire and does not create an I2C bus.
GI22 changes the existing immutable identity and slave count, so both profile
mismatch directions fail before functional state can resume. Its on-only
`qcom-sm8250-geni-i2c/data-v1` subsection carries byte progress, RX FIFO, held
address/direction, armed descriptors, counters and the finite timer deadline.
The existing provider-clock/reset checks remain in force.

The endpoint binds its address, all configured raw sample words, and its word
transaction state. Incoming malformed profile, samples, address, FIFO lengths,
descriptor progress or bus/phase disagreement is rejected. Active goals bind
to the locked length registers; TX FIFO byte position and slave word positions
bind to actual completed-byte counts. A future deadline cannot exceed one
programmed byte interval from current virtual time; an already due deadline
may settle normally. The GPIO/GCC wiring
uses the original shared wrapper reset fanout and clock indices; it does not
replace the UART's reset destination.

## Validation checkpoints

The complete implementation and the source59 boundary corrections were built
by normal Ninja dependency compilation as full16, with no foreign object
overlay. Its source tree is `c53e4084371614892bb40f7496b917f0a8e43ef8` and its
binary SHA-256 is
`873f4b7df8792c6d6338de936ab0248ac5bcee129d005d51cb745933f66db7a8`.
The integrated machine passed paused initialization, type registration, QMP,
SMCCC and normal shutdown checks. The build receipt SHA-256 is
`96595401acd58afc1e5c20eb0903d20429d4d01ba3b42558a93fce2534019ce2`.

The unchanged GI21 regression suite then passed all 76 checks across 76 QEMU
processes in 260.175 seconds. The binary and test inputs were unchanged, and
process cleanup was verified. Its controller receipt SHA-256 is
`b8960b92fe10a70bf159a759a4ecd64b5d7c6ae5890144918ce00516498ccf0f`,
and the underlying result SHA-256 is
`b288a57030663167b5576660d737c09382b77995d2d75dcda4c980d107741944`.
This result applies to the default GI21 profile.

The independent [normal transaction suite](../tests/test_mm8013_normal.py)
passed **20/20 checks** on this same frozen binary in 3.909401 seconds, across
three QEMU processes. It covers UNKNOWN control, synthetic raw words,
little-endian FIFO/repeated START/combined operations, complete charge-voltage
writes, and real nonidentity SMMU DMA at SID `0x5a3`. The TX payload reaches the
endpoint and the RX word reaches the mapped RAM page while its tail remains
unchanged. Two actual, unmodified streams preserve an active queued read and
an idle state; both targets continue normal word operations. All children
exit through acknowledged QMP quit and are reaped. See the
[normal runtime evidence](../evidence/mm8013-normal-runtime.json).

The two initial fixture failures remain recorded: DMA completion was first
polled through the FIFO DONE bit, then a zero-length QTest clock advance was
incorrectly used as a clock query. The accepted test uses direction-specific
DMA DONE and the actual returned positive clock advances. No model change was
made for these fixture corrections.

An unchanged-input Android observation then ran for a bounded 360.892 seconds
with this profile and **no raw samples**. The original kernel reports
`mm8013_probe success!` at guest 5.762623 seconds, `/init` at 8.062781,
first-stage init at 8.815433, and second-stage init at 55.644750. Ueventd
coldboot completes at 81.655174. The last init action waits for the
`msm_11ad_proxy` modprobe service; absent SOC word `0x2c` remains an explicit
NACK/-107. The observer ends by normal host QMP quit without an observed kernel
failure. This is userspace progress, not boot-complete or display validation.
The captured ramdisk contains Magisk; all captured input bytes were retained.
Full provenance qualifications and retained earlier failures are in the
[full16 evidence](../evidence/docbulk-full16-runtime.json) and
[original-input history](../evidence/docbulk-original-input-observation.json).

New-profile malformed migration cases have only source-review coverage at this
checkpoint. A broader concurrent task was stopped by platform safety review
with the generic reason possible cybersecurity risk; the system supplied no
specific command. That task was not resumed or counted as passed. The normal
suite above is a separate, narrower validation using valid operations and
unchanged QEMU-produced streams.
