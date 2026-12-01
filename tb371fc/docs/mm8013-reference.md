> **Historical branch report.** This document records the pre-integration `11e00` implementation and its original runtime observations. For current emulator behavior and the retained replacement models, see [the integration note](stockboot-11e00-integration.md). Original source: [`e33e65fb`](https://github.com/cyjin-yl/qemu-tb371fc/tree/e33e65fbecf4ef58c9569e0995ef4fcd7f2a1530).

# TB371FC MM8013 and GENI FIFO reference

`-machine tb371fc,geni-i2c-enabled=on,mm8013-reference=on` attaches
one digital MM8013 reference at GENI SE3, address `0x55`. The default is off.
The reference enables the separate GENI FIFO profile only on SE3; the other
controllers retain their existing empty-bus behavior. No kernel, device tree,
ramdisk or LUN image is changed to make this driver probe.

## Original evidence

The captured full DT, SHA-256
`5114262a0dea5ef82b53db69b3d489ddbe57040e1a50b57365e87a28d2946207`,
contains `/soc/i2c@98c000/mitsumi,mm8013@55`, compatible
`mitsumi,mm8013c06`, `reg = <0x55>`, status `ok`. The controller has a
`0x4000` aperture at `0x0098c000`, SPI 604, and becomes Linux I2C bus 1.
The original PMIC `qcom,fg-gen4` node is disabled.

The original 37,445,648-byte Image has SHA-256
`ef9e7b5cdb9ef3c66977a04d6b6e21cf83e83f2f45476390c861827d1bb1cf0f`.
With `_text = 0xffffff8008080000`, its `mm8013_probe` is at
`0xffffff8008beb478`. Its inlined device check writes SMBus word `0x0008`
to command `0x00`, sleeps 4 ms, and reads the word back. The separate
`hq_batt_id_get` at `0xffffff8008beb310` accepts values `0x0101..0x0103`.

In the observed stock02 run the write/read operations returned `-107`
(address NACK) three times. The original probe stores the allocated chip
pointer globally before checking the device, then frees it on failure
without clearing the global. A subsequent power-supply workqueue calls
`hq_batt_id_get` through this stale pointer. This model supplies the missing
bus endpoint so the normal probe can complete; it does not alter that
kernel failure path.

The stock02 printk evidence has SHA-256
`d63344bd843407ff1e7657452107d28d5e25eeb9c23c4eccd9d1d15e60a5d991`.
The battery Oops was in PID 413, `kworker/6:7`, not PID 1. The observer
stopped QEMU after workqueue Oopses; this observation was not a kernel
panic or proof that the kernel could no longer advance.

## Protocol sources

The upstream Linux MM8013 source at commit
`865730eec5435ce40a5dc3c615077d04c8f95098` defines battery ID `0x0101`,
control subcommand `0x0008`, and little-endian 16-bit register data:

https://raw.githubusercontent.com/torvalds/linux/865730eec5435ce40a5dc3c615077d04c8f95098/drivers/power/supply/mm8013.c

Its content SHA-256 is
`f9eac483c633b0dc130f1b0a6b7cc0e31b4c7b253740a911f35cb72fd4a2ecdd`.
It is a protocol reference, not the original Lenovo driver. In particular,
the original Image reads full charge capacity from `0x12` rather than the
upstream `0x0e`, reads health from `0x2e`, and reads/writes charging voltage
at `0x30`. Original `0x30` reads multiply raw mV by 1000; property writes
divide microvolts by 1000 before writing the SMBus word. Its current helper
interprets `0x14` as signed 16-bit mA and multiplies by 1000, without applying
the upstream driver's sign reversal.

GENI FIFO sequencing follows the Lenovo public source at commit
`9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`:

https://raw.githubusercontent.com/tem423/android_kernel_lenovo_tb371fc/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/i2c/busses/i2c-qcom-geni.c

SHA-256: `3b9561a5ce7420da2102ce11f2a2e68eed16df3347d2b9fbe91770ef3f29b4a8`.

https://raw.githubusercontent.com/tem423/android_kernel_lenovo_tb371fc/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/include/linux/qcom-geni-se.h

SHA-256: `ff0313eaa597c87be8dc83fc7f9befc89ec0bdf26889f98aa1a5652ce980dff7`.

The driver chooses FIFO for messages of at most 32 bytes. It starts
`M_CMD` before enabling the TX watermark. The IRQ handler packs up to four
bytes into each little-endian FIFO word, disables the watermark after the
last word, acknowledges the old IRQ status, and waits for `CMD_DONE`.
Read Word is a command-only write with `STOP_STRETCH`, followed by a read
command and repeated START. Receive status provides word count, `RX_LAST`,
and the last word's byte count; the completion IRQ follows actual data.

The SMBus transaction definitions are also documented at:
https://docs.kernel.org/i2c/smbus-protocol.html

## Explicit reference values

All telemetry values below are synthetic. ID `0x0101` selects a source-known
reference identity; it does not identify the tablet's physical battery.
The model has no analog charging, discharge simulation, cell balancing,
thermal behavior, or battery firmware/data-flash programming.

| Command | Reference raw value | Meaning |
| --- | ---: | --- |
| `0x00` | `0`, then `0x0101` after control `0x0008` | Battery-ID response |
| `0x06` | 2981 | Temperature, decikelvin |
| `0x08` | 3800 | Voltage, mV |
| `0x0a` | 0 | No alarm flags |
| `0x0c` | 2000 | Nominal remaining capacity, mAh |
| `0x0e`, `0x12` | 4000 | Full charge capacity, mAh |
| `0x14` | 0 | Signed current, mA |
| `0x16`, `0x18` | `0xffff` | Time estimate unavailable |
| `0x1e` | 0 | Maximum load current |
| `0x2a` | 0 | Cycle count |
| `0x2c` | 50 | State of charge, percent |
| `0x2e` | 100 | State of health, percent |
| `0x30` | 4200 at reset | Writable 16-bit digital mV latch |
| `0x3c` | 4000 | Design capacity, mAh |

## Transaction and controller boundaries

The slave accepts command bytes only for the listed registers. Writes to
read-only registers, unknown commands, and control subcommands other than
`0x0008` return I2C NACK. A complete write is staged until STOP; a short,
overlong, canceled or rejected write does not change the ID response or
charging-voltage latch. A Read Word requires a command-only write followed
by repeated START. Data is low byte first. STOP clears transaction state,
while committed control response and charging voltage persist. The QEMU
I2C receive callback cannot NACK extra master-generated read clocks; after
the two defined bytes it releases the reference bus as `0xff`, without
wrapping or advancing into another register. SMBus block/PEC operations are
not implemented.

The optional GENI FIFO path supports write, read and address-only commands,
packed 8-bit words, and up to 64 payload bytes (the declared FIFO depth).
It routes through QEMU I2C rather than recognizing MM8013 addresses itself.
Other slave addresses receive normal address NACK. General call, changing
addresses while STOP_STRETCH holds the bus, DMA/GSI payload, and unsupported
command/format combinations are rejected. Unknown MMIO offsets remain bus
errors. There is no unconditional command success, DMA_DONE, or fabricated
IRQ independent of a bus operation.

The original empty-bus profile and its 305-byte base migration state are
unchanged when the new option is off. The FIFO profile has its own immutable
identity, checks the attached slave count, and migrates completed RX FIFO
data and byte counters in an optional subsection. The board also checks the
MM8013 on/off configuration. Migration during an active or STOP_STRETCH-held
transaction returns `EBUSY`; it does not silently drop or replay a half
transaction. Reset/abort clears FIFO and transaction state; the peripheral's
committed values reset only on its device reset.

## Original-kernel qualification

The compiled candidate passes all 46 USB checks, all 11 original GENI/native
SE4 regression groups, and the three independent MM8013 FIFO fixtures
(default absent, reference protocol boundaries, and idle migration restore).
Busy and bus-held migration are rejected; the three owned MM8013 QEMU
processes quit and are reaped normally. The detailed summaries are in
[`qualified.json`](evidence/2026-11-29/mm8013-reference/qualified.json).

The unchanged original kernel, DT, ramdisk, bootargs and six backing LUNs
were then used once with fresh QCOW2 overlays (`stock03`). The actual vendor
driver prints:

```text
[7.674727] mm8013_probe start!
[7.686619] mm8013_checkdevice, count=2, ret=0x101
[7.686680] mm8013_probe success!
```

The old battery-client use-after-free is not observed. A different worker
reports UFS HIBERN8-exit failure with HCE/HCS zero at 7.486295 seconds, then
faults while dumping an unsupported PHY word. These are asynchronous paths:
the MM8013 probe still completes after that first workqueue Oops. The runner
requests QMP quit on Oops and QEMU exits 0; no kernel panic is observed.
Primary USB pre-emphasis access and Android first-stage userspace are not
established by this run. The UFS runtime-restoration fault remains a separate
follow-up. Original LUNs remain read-only backing files; the candidate and
sealed input identities are unchanged.

See [`original-stock03.json`](evidence/2026-11-29/mm8013-reference/original-stock03.json)
for the exact evidence hashes and observations.
